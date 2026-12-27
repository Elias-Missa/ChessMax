"""Stable game identity for review/insights persistence (Insights.md B.2)."""

from __future__ import annotations

import hashlib
import io
import re
from typing import Any

import chess
import chess.pgn

_CHESSCOM_ID_RE = re.compile(
    r"chess\.com/(?:game|live/game)/(?:live/)?(\d+)",
    re.IGNORECASE,
)
_LICHESS_ID_RE = re.compile(
    r"lichess\.org/([a-zA-Z0-9]{8,12})",
    re.IGNORECASE,
)


def chesscom_game_id(meta_or_url: str | dict[str, Any]) -> str | None:
    """``chesscom:<uuid-or-numeric-id>``, or ``None`` when nothing identifies it."""

    if isinstance(meta_or_url, dict):
        raw = meta_or_url.get("game_id") or meta_or_url.get("url") or ""
    else:
        raw = meta_or_url
    raw = str(raw).strip()
    if not raw:
        return None
    match = _CHESSCOM_ID_RE.search(raw)
    if match:
        return f"chesscom:{match.group(1)}"
    return f"chesscom:{raw}"


def lichess_game_id(url_or_id: str) -> str | None:
    if not url_or_id.strip():
        return None
    match = _LICHESS_ID_RE.search(url_or_id)
    if match:
        return f"lichess:{match.group(1)}"
    return f"lichess:{url_or_id.strip()}"


def pgn_san_hash(pgn: str) -> str:
    """SHA-256 of the normalized SAN move list (strip comments/clocks/anns).

    A game from a set-up position also hashes that position: the same few moves
    can be legal from two different ones. Ordinary games hash the moves alone,
    so every id already stored stays valid.
    """

    game = chess.pgn.read_game(io.StringIO(pgn))
    if game is None:
        digest = hashlib.sha256(pgn.strip().encode("utf-8")).hexdigest()
        return f"pgn:{digest}"
    board = game.board()
    sans: list[str] = []
    for move in game.mainline_moves():
        sans.append(board.san(move))
        board.push(move)
    payload = " ".join(sans)
    start = game.board()
    if start.epd() != chess.Board().epd():
        payload = f"{start.epd()}|{payload}"
    digest = hashlib.sha256(payload.encode("utf-8")).hexdigest()
    return f"pgn:{digest}"


def resolve_game_id(
    *,
    source: str,
    pgn: str,
    meta: dict[str, Any] | None = None,
    url: str | None = None,
    user_id: int | None = None,
) -> str:
    """Pick a stable game_id from source + available identifiers.

    The site's own id wins. Otherwise keep distinct PGNs, including clocks
    and headers. A move hash alone aliases different games.
    """

    meta = meta or {}
    found = None
    if source == "chesscom":
        found = chesscom_game_id(meta) or chesscom_game_id(url or "")
    elif source == "lichess":
        found = lichess_game_id(url or meta.get("url") or meta.get("game_id") or "")
    if found:
        return found
    text = "\n".join(line.rstrip() for line in pgn.strip().splitlines())
    digest = hashlib.sha256(text.encode("utf-8")).hexdigest()
    return f"pgn:{user_id}:{digest}" if user_id is not None else f"pgn:{digest}"


def is_game_link(url: str) -> bool:
    return bool(re.fullmatch(
        r"https://(?:www\.)?(?:chess\.com/(?:game|live/game)/(?:live/|daily/)?\d+"
        r"|lichess\.org/[a-zA-Z0-9]{8}(?:[a-zA-Z0-9]{4})?(?:/black|/white)?)/?(?:[?#].*)?",
        url, re.IGNORECASE,
    ))


def game_url(pgn: str | None) -> str | None:
    """The game's page, from the header each site writes it in."""

    match = re.search(r'^\[(?:Link|Site)\s+"(https://[^"]+)"\]', pgn or "", re.MULTILINE)
    return match.group(1) if match else None


def result_from_chesscom(meta: dict[str, Any]) -> str | None:
    """Map Chess.com per-side results to ``1-0`` / ``0-1`` / ``1/2-1/2``."""

    white = str(meta.get("white_result") or "")
    black = str(meta.get("black_result") or "")
    wins = {"win"}
    losses = {"checkmated", "timeout", "resigned", "abandoned", "lose"}
    draws = {"agreed", "repetition", "stalemate", "insufficient", "50move", "timevsinsufficient"}
    if white in wins or black in losses:
        return "1-0"
    if black in wins or white in losses:
        return "0-1"
    if white in draws or black in draws:
        return "1/2-1/2"
    return None
