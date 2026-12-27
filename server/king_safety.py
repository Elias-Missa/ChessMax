"""A short lesson, then a check for immediate mating threats in real games."""

from __future__ import annotations

import json
import sqlite3
from typing import Any

import chess

# Stable names keep first attempts meaningful if the order changes.
EXAMPLES = {
    "bishop": (
        "r1bqkbnr/pppp1ppp/2n5/4p2Q/2B1P3/8/PPPP1PPP/RNB1K1NR b KQkq - 3 3",
        "Nf6", "g6",
        "The bishop on c4 protects f7. Block the queen’s path with g6 before chasing it.",
    ),
    "knight": (
        "r1bqkbnr/pppp1ppp/2n5/4p2Q/4P3/2N5/PPPP1PPP/R1B1KBNR b KQkq - 3 3",
        "Nf6", None,
        "The bishop is still on f1. If White tries Qxf7+, the king can take the queen.",
    ),
    "escape": (
        "4r1k1/5ppp/8/8/8/7P/R4PP1/6K1 w - - 0 1", "Ra7", None,
        "The h-pawn has moved. After Re1+ the king can escape to h2.",
    ),
    "back-rank": (
        "4r1k1/5ppp/8/8/8/8/R4PPP/6K1 w - - 0 1", "Ra7", "h3",
        "All three pawns trap the king. Give it an escape square on h2 with h3.",
    ),
}


def _mate(board: chess.Board) -> str | None:
    for move in board.legal_moves:
        board.push(move)
        mate = board.is_checkmate()
        board.pop()
        if mate:
            return board.san(move)
    return None


def lesson(connection: sqlite3.Connection, user_id: int) -> dict[str, Any]:
    results = dict(connection.execute(
        "SELECT example, correct FROM safety_checks WHERE user_id = ?", (user_id,),
    ))
    return {
        "positions": [{"id": key, "fen": fen, "candidate": candidate}
                      for key, (fen, candidate, _, _) in EXAMPLES.items()],
        "first": {key: bool(results[key]) for key in EXAMPLES if key in results},
    }


def answer(connection: sqlite3.Connection, user_id: int, key: str, allows: bool) -> dict[str, Any]:
    fen, candidate, defense, why = EXAMPLES[key]
    board = chess.Board(fen)
    board.push_san(candidate)
    mate = _mate(board)
    correct = bool(mate) == allows
    with connection:
        connection.execute(
            "INSERT OR IGNORE INTO safety_checks (user_id, example, correct) VALUES (?, ?, ?)",
            (user_id, key, correct),
        )
    return {"correct": correct, "mate": mate, "defense": defense, "why": why,
            "first": lesson(connection, user_id)["first"]}


def _threat(fen: str, played: str) -> dict[str, Any] | None:
    """A standing mate threat, with at least one way out. Ignore checks.

    A null move asks what the opponent could do if given the turn. It also
    clears en passant. The actual reply is checked independently after play.
    """
    board = chess.Board(fen)
    if not board.is_valid() or board.is_check() or board.is_game_over():
        return None
    board.push(chess.Move.null())
    threat = _mate(board)
    board.pop()
    if not threat:
        return None
    move = board.parse_uci(played)
    if not move:
        return None
    san = board.san(move)
    board.push(move)
    reply = _mate(board)
    board.pop()
    if reply:
        for alternative in board.legal_moves:
            board.push(alternative)
            safe = _mate(board) is None
            board.pop()
            if safe:
                break
        else:
            return None  # Forced mate would not measure a player's choice.
    return {"threat": threat, "played": san, "reply": reply}


def check_games(connection: sqlite3.Connection, user_id: int) -> dict[str, Any]:
    """Compare up to ten reviewed games on each side of the first completed set."""
    times = dict(connection.execute(
        "SELECT example, answered_at FROM safety_checks WHERE user_id = ?", (user_id,),
    ))
    if not EXAMPLES.keys() <= times.keys():
        return {"ready": False}
    cutoff = max(times[k] for k in EXAMPLES)
    report: dict[str, Any] = {"ready": True, "since": cutoff}
    for name, op in (("before", "<"), ("after", ">")):
        games = connection.execute(
            "SELECT r.game_id, r.review_id, g.played_at FROM best_reviews r "
            "JOIN games g ON g.game_id = r.game_id WHERE r.user_id = ? "
            f"AND length(g.played_at) > 10 AND datetime(g.played_at) {op} datetime(?) "
            "ORDER BY g.played_at DESC LIMIT 10", (user_id, cutoff),
        ).fetchall()
        examples = []
        for game in games:
            for row in connection.execute(
                "SELECT ply, detail FROM review_moves WHERE review_id = ? "
                "AND is_user_move = 1 AND detail IS NOT NULL ORDER BY ply", (game["review_id"],),
            ):
                try:
                    detail = json.loads(row["detail"])
                    hit = _threat(detail["fen_before"], detail["move_uci"])
                except (KeyError, ValueError, TypeError):
                    continue  # Old partial reviews lack a usable board.
                if hit:
                    examples.append(dict(hit, game_id=game["game_id"], ply=row["ply"]))
        report[name] = {"games": len(games), "examples": examples}
    return report
