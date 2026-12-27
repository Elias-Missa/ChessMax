"""The player's real games checked against their repertoire.

Each game leaves the repertoire somewhere, and who left it decides what to do:
the player forgot a saved move (practise it), the opponent played something not
covered (add an answer), or the saved line simply ended (extend it).

A saved move that was played, or missed, in a game counts as practice once.
"""

from __future__ import annotations

import sqlite3
from collections import defaultdict
from datetime import datetime, timezone
from typing import Any

import chess

from core.openings import named_position
from server import book_report, practice
from server.insights_pro import opening_family, user_points
from server.replay import mainline, position_keys

YOU, THEY, END = "you", "they", "end"
#: Half-moves of a game that are compared.
PLIES = 40


def check(
    connection: sqlite3.Connection, user_id: int, *, color: str, limit: int = 60
) -> dict[str, Any]:
    """Where the last games with one colour left the repertoire."""

    book = book_report.load_book(connection, user_id, color)
    rows = connection.execute(
        """
        SELECT g.game_id, g.pgn, g.result, g.played_at, g.white_name, g.black_name
        FROM best_reviews r JOIN games g ON g.game_id = r.game_id
        WHERE r.user_id = ? AND r.user_color = ?
        ORDER BY COALESCE(g.played_at, r.created_at) DESC LIMIT ?
        """,
        (user_id, color, limit),
    ).fetchall()
    exits: dict[tuple[str, str, str | None], dict[str, Any]] = {}
    counts: dict[str, int] = defaultdict(int)
    kept: list[int] = []
    for row in rows:
        line = mainline(str(row["pgn"] or ""))
        if line is None or not line.from_start or not book.edges:
            continue
        keys = position_keys(str(row["pgn"]), PLIES)
        found = _exit(book, keys, line.moves)
        if found is None:
            counts["whole"] += 1
            continue
        index, who = found
        counts[who] += 1
        kept.append(sum(1 for key in keys[:index] if key in book.spots and book.spots[key].mine))
        spot, played = book.spots[keys[index]], line.moves[index]
        entry = exits.setdefault((who, spot.key, played if who != END else None), {
            "who": who, "fen": spot.fen, "path": list(line.moves[:index]), "played": played,
            "played_san": chess.Board(spot.fen).san(chess.Move.from_uci(played)),
            "saved": [
                {"uci": uci, "san": chess.Board(spot.fen).san(chess.Move.from_uci(uci))}
                for uci, _ in spot.moves
            ],
            "opening": _name(keys[: index + 2]), "games": [], "points": 0.0,
        })
        points = user_points(row["result"], color)
        entry["points"] += points if points is not None else 0.5
        entry["games"].append({
            "game_id": row["game_id"], "ply": index + 1, "played_at": row["played_at"],
            "opponent": row["black_name"] if color == "white" else row["white_name"],
        })
    found = sorted(exits.values(), key=lambda e: (-len(e["games"]), e["points"] / len(e["games"])))
    for entry in found:
        entry["n"] = len(entry["games"])
        entry["score"] = entry.pop("points") / entry["n"]
        entry["games"] = entry["games"][:5]
    return {
        "color": color, "games": len(rows), "has_book": bool(book.edges),
        "counts": {who: counts[who] for who in (YOU, THEY, END, "whole")},
        "lasted": round(sum(kept) / len(kept), 1) if kept else None,
        "exits": found[:40],
    }


def _exit(
    book: book_report.Book, keys: tuple[str, ...], moves: tuple[str, ...]
) -> tuple[int, str] | None:
    """``(index of the move that left, who left)``, or ``None`` if the game ended first."""

    left: tuple[int, str] | None = None
    for index, uci in enumerate(moves[:PLIES]):
        spot = book.spots.get(keys[index])
        if spot is None:
            continue  # out of the repertoire, unless another move order comes back
        left = None
        if not spot.moves:
            left = (index, END)
        elif uci not in dict(spot.moves):
            left = (index, YOU if spot.mine else THEY)
    return left


def _name(keys: tuple[str, ...]) -> str:
    name = "Unnamed"
    for key in keys:
        known = named_position(key)
        name = opening_family(known.name) if known else name
    return name


def count_as_practice(connection: sqlite3.Connection, user_id: int) -> int:
    """Move the cards of saved moves that came up in new games. Returns how many."""

    games = connection.execute(
        """
        SELECT g.game_id, g.pgn, g.played_at, r.user_color
        FROM best_reviews r JOIN games g ON g.game_id = r.game_id
        LEFT JOIN opening_games_seen s ON s.user_id = r.user_id AND s.game_id = r.game_id
        WHERE r.user_id = ? AND s.game_id IS NULL AND g.played_at IS NOT NULL
        ORDER BY g.played_at
        """,
        (user_id,),
    ).fetchall()
    if not games:
        return 0
    practice.sync_repertoire(connection, user_id)
    cards = {
        row["ref"]: dict(row) for row in connection.execute(
            "SELECT id, ref, accepted, last_at, created_at FROM practice_cards "
            "WHERE user_id = ? AND kind = ? AND from_book = 1 AND retired = 0",
            (user_id, practice.REPERTOIRE),
        )
    }
    moved = 0
    for game in games:
        played_at = _time(game["played_at"])
        line = mainline(str(game["pgn"] or ""))
        if played_at is not None and line is not None and line.from_start:
            for key, uci in zip(position_keys(str(game["pgn"]), PLIES), line.moves):
                card = cards.get(f"{game['user_color']}:{key}")
                # A game from before the move was saved, or before it was last
                # practised, says nothing about what is remembered now.
                since = card and (_time(card["last_at"]) or _time(card["created_at"]))
                if not card or since is None or played_at <= since:
                    continue
                known = uci in str(card["accepted"]).split()
                practice.record(
                    connection, user_id, card["id"], remembered=known, move=uci, now=played_at,
                    source="game",
                )
                card["last_at"] = played_at.isoformat()
                moved += 1
                if not known:
                    break
    with connection:
        connection.executemany(
            "INSERT OR IGNORE INTO opening_games_seen (user_id, game_id) VALUES (?, ?)",
            [(user_id, game["game_id"]) for game in games],
        )
    return moved


def _time(text: Any) -> datetime | None:
    try:
        found = datetime.fromisoformat(str(text or "").replace("Z", "+00:00"))
    except ValueError:
        return None
    return found if found.tzinfo else found.replace(tzinfo=timezone.utc)


__all__ = ["check", "count_as_practice"]
