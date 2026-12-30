"""The app on a fresh database with a few known positions, for the browser tests.

``python tests/browser/serve.py [port]``. Stockfish is the real one; Chess.com
is replaced by the games in ``games.json``, played by ``demo_player``.
"""

from __future__ import annotations

import json
import sqlite3
import sys
import tempfile
import urllib.parse
from collections import Counter
from datetime import datetime, timedelta, timezone
from functools import lru_cache
from pathlib import Path
from zlib import crc32

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))

import chess  # noqa: E402
import uvicorn  # noqa: E402
from fastapi import Depends  # noqa: E402
from fastapi.routing import APIRoute  # noqa: E402

from core import openings  # noqa: E402
from pipeline.seed_demo import DEMO_POSITIONS, DemoPosition, seed_demo_positions  # noqa: E402
from server import db, opening_cache, practice, safe_moves, tablebase  # noqa: E402
from server.reviews import GRADING_VERSION  # noqa: E402
from server.deps import current_user, get_connection  # noqa: E402
from server.main import create_app  # noqa: E402

POSITIONS = (
    *DEMO_POSITIONS,
    DemoPosition(  # 1.c8=N is mate; a queen is not even check.
        fen="rb6/k1P5/p1K5/8/8/8/8/8 w - - 0 1", classification="tactical",
        best_move="c7c8n", solution_moves="c7c8n", themes="underPromotion",
    ),
    DemoPosition(  # Black to move and mate in one.
        fen="6k1/5ppp/8/8/8/2r5/5PPP/6K1 b - - 0 1", classification="tactical",
        best_move="c3c1", solution_moves="c3c1", themes="testMiss",
    ),
)


def chesscom(url: str, _agent: str) -> dict:
    now = datetime.now(timezone.utc)
    games: dict[str, list[dict]] = {}
    for stored in json.loads((Path(__file__).parent / "games.json").read_text()):
        played = now - timedelta(days=stored["days_ago"])
        games.setdefault(played.strftime("%Y/%m"), []).append(
            {**stored, "end_time": int(played.timestamp())}
        )
    if url.endswith("/archives"):
        return {"archives": [f"https://api.chess.com/pub/player/demo_player/games/{m}" for m in sorted(games)]}
    return {"games": games.get("/".join(url.split("/")[-2:]), [])}


@lru_cache(maxsize=1)
def popularity() -> dict[str, Counter[str]]:
    """How many named openings go through each move, as a stand-in for how often it is played."""

    out: dict[str, Counter[str]] = {}
    for opening in openings._load()[1].values():
        board = chess.Board()
        for uci in opening.moves:
            out.setdefault(board.epd(), Counter())[uci] += 1
            board.push_uci(uci)
    return out


def explorer(url: str, _agent: str) -> dict:
    """Lichess's opening statistics. The scores are made up but always the same."""

    query = urllib.parse.parse_qs(urllib.parse.urlparse(url).query)
    board = chess.Board(query["fen"][0])
    rows = []
    for uci, lines in popularity().get(board.epd(), Counter()).most_common(12):
        games = 20 * lines
        white = games * (40 + crc32(f"{board.epd()} {uci}".encode()) % 16) // 100
        draws = games // 10
        rows.append({
            "uci": uci, "san": board.san(chess.Move.from_uci(uci)),
            "white": white, "draws": draws, "black": games - white - draws, "averageRating": 1650,
        })
    return {"moves": rows, "topGames": [], **{k: sum(r[k] for r in rows) for k in ("white", "draws", "black")}}


#: One position where the player's move allows mate, one where mate is threatened.
MISTAKES = (
    ("rnbqkbnr/pppp1ppp/8/4p3/8/5P2/PPPPP1PP/RNBQKBNR w KQkq - 0 2", "g2g4", "e2e4"),
    ("r1bqkbnr/pppp1ppp/2n5/4p2Q/2B1P3/8/PPPP1PPP/RNB1K1NR b KQkq - 3 3", "g8f6", "g7g6"),
)


#: A knight fork missed in the game, with more of the engine's line than it takes.
MISSED_FORK = (
    "8/5Pkp/8/1p3P1P/4n3/1B6/8/5K2 b - - 0 47", "e4f6", "e4d2 f1e1 d2b3 e1d1 b5b4 d1c2",
)


def add_mistakes(
    connection: sqlite3.Connection = Depends(get_connection),
    user: sqlite3.Row = Depends(current_user),
) -> dict[str, int]:
    """Give the signed-in account the two mistakes, as a report would."""

    return _add(connection, user, MISTAKES)


def add_remembered(
    connection: sqlite3.Connection = Depends(get_connection),
    user: sqlite3.Row = Depends(current_user),
) -> dict[str, int]:
    """A missed and an allowed tactic, last answered three days ago and due now."""

    added = _add(connection, user, (MISSED_FORK, MISTAKES[0]))
    practice.sync_mistakes(connection, int(user["id"]))
    connection.execute(
        "UPDATE practice_cards SET reps = 1, stability = 3, difficulty = 5, last_correct = 1, "
        "last_at = strftime('%Y-%m-%dT%H:%M:%SZ', 'now', '-3 days'), "
        "due_at = strftime('%Y-%m-%dT%H:%M:%SZ', 'now', '-1 hour') WHERE user_id = ?", (user["id"],),
    )
    connection.commit()
    return added


def _add(
    connection: sqlite3.Connection, user: sqlite3.Row, mistakes: tuple[tuple[str, str, str], ...]
) -> dict[str, int]:
    run = connection.execute(
        "INSERT INTO mistake_runs (user_id, chesscom_user, since_date) VALUES (?, 'x', '2026-01-01')",
        (user["id"],),
    ).lastrowid
    for fen, played, line in mistakes:
        side = fen.split()[1]
        connection.execute(
            "INSERT INTO mistake_puzzles (user_id, run_id, bucket, fen, side_to_move, user_color, "
            "best_move, solution_moves, user_actual_move, eval_before_cp, eval_best_cp, "
            "eval_played_cp, ply_number, opponent) "
            "VALUES (?, ?, 'blunder', ?, ?, ?, ?, ?, ?, 0, 0, -9000, 1, 'a rival')",
            (user["id"], run, fen, side, side, line.split()[0], line, played),
        )
    connection.commit()
    return {"added": len(mistakes)}


#: Real answers of the endgame tables, for the exercises that are played here.
TABLES = json.loads((ROOT / "tests" / "tablebase.json").read_text())


def tables(fen: str) -> dict:
    if fen not in TABLES:
        raise OSError("not recorded")
    return TABLES[fen]


def add_safe_moves(
    connection: sqlite3.Connection = Depends(get_connection),
    user: sqlite3.Row = Depends(current_user),
) -> dict[str, int]:
    """One move that hangs the queen and one that is fine, newest first."""

    connection.executemany(
        "INSERT INTO safe_moves (user_id, ref, fen, move, reply, safe) VALUES (?, ?, ?, ?, ?, ?)",
        [
            (user["id"], "t:1", "r1bqkbnr/pppp1ppp/2n5/4p3/2B1P3/5Q2/PPPP1PPP/RNB1K1NR w KQkq - 0 4",
             "f3f6", "g8f6 b1c3", 0),
            (user["id"], "t:2", "r1bqkbnr/pppp1ppp/2n5/1B2p3/4P3/5N2/PPPP1PPP/RNBQK2R w KQkq - 0 4",
             "b5c6", "d7c6 e1g1", 1),
        ],
    )
    connection.commit()
    return {"added": 2}


def add_game(
    connection: sqlite3.Connection = Depends(get_connection),
    user: sqlite3.Row = Depends(current_user),
) -> dict[str, str]:
    """A game lost just now, reviewed, with one move that mattered."""

    game = f"test:{user['id']}"
    connection.execute(
        "INSERT INTO games (game_id, source, pgn, white_name, black_name, result, played_at) "
        "VALUES (?, 'pgn', '1. e4 e5 2. Qh5 Nf6 0-1', 'me', 'a rival', '0-1', "
        "strftime('%Y-%m-%dT%H:%M:%SZ', 'now', '-1 hour'))", (game,),
    )
    connection.execute(
        "INSERT INTO reviews (review_id, user_id, game_id, user_color, status, depth_tier, grading_version) "
        "VALUES (?, ?, ?, 'white', 'complete', 'shallow', ?)", (game, user["id"], game, GRADING_VERSION),
    )
    board = chess.Board()
    for ply, (san, loss, best) in enumerate((
        ("e4", 0, ["e4", "e5"]), ("e5", 0, ["e5", "Nf3"]),
        ("Qh5", 14, ["Nf3", "Nc6"]), ("Nf6", 0, ["Nf6", "Qxe5+"]),
    ), 1):
        fen, move = board.fen(), board.parse_san(san)
        board.push(move)
        first = chess.Board(fen).parse_san(best[0]).uci()
        connection.execute(
            "INSERT INTO review_moves (review_id, ply, san, is_user_move, phase, classification, "
            "win_prob, delta_w, time_spent, detail) VALUES (?, ?, ?, ?, 'opening', ?, 0.5, ?, 4, ?)",
            (game, ply, san, ply % 2, "mistake" if loss else "best", loss, json.dumps({
                "fen_before": fen, "fen_after": board.fen(), "move_uci": move.uci(), "eval_cp": 20,
                "top_lines": [{"uci": first, "san": best[0], "eval_cp": 20, "pv_san": best}],
                # Without it the app would look again, and grade these made-up numbers anew.
                **({"again": {"best": best, "reply": ["Nf6"]}, "tactics": []} if loss else {}),
            })),
        )
    connection.commit()
    return {"game_id": game}


def add_skills(
    connection: sqlite3.Connection = Depends(get_connection),
    user: sqlite3.Row = Depends(current_user),
) -> dict[str, int]:
    """Twelve games missing a fork, a puzzle, then twelve games finding it but for the last."""

    fen, played, line = MISSED_FORK
    sans = _sans(fen, line)
    position = connection.execute("SELECT id FROM positions LIMIT 1").fetchone()[0]
    connection.execute(
        "INSERT INTO attempts (user_id, position_id, user_move, eval_loss, grade, user_rating_before, "
        "user_rating_after, solved, timestamp) VALUES (?, ?, 'x', 0, 'best', 1500, 1500, 1, datetime('now', '-20 days'))",
        (user["id"], position),
    )
    for i in range(24):
        found, game = 12 <= i < 23, f"skill:{user['id']}:{i}"
        connection.execute(
            "INSERT INTO games (game_id, source, pgn, white_name, black_name, result, time_class, time_control, "
            "played_at) VALUES (?, 'pgn', ?, 'a rival', 'me', '1-0', 'rapid', '600', "
            "strftime('%Y-%m-%dT%H:%M:%SZ', 'now', ?))",
            (game, f'[SetUp "1"]\n[FEN "{fen}"]\n\n47... {sans[0] if found else "Nf6"} 1-0', f"-{40 - i if i < 12 else 24 - i} days"),
        )
        connection.execute(
            "INSERT INTO reviews (review_id, user_id, game_id, user_color, status, depth_tier, grading_version) "
            "VALUES (?, ?, ?, 'black', 'complete', 'shallow', ?)", (game, user["id"], game, GRADING_VERSION),
        )
        connection.execute(
            "INSERT INTO review_moves (review_id, ply, san, is_user_move, phase, classification, win_prob, "
            "delta_w, volatility, detail) VALUES (?, 1, ?, 1, 'endgame', ?, 0.6, ?, 50, ?)",
            (game, sans[0] if found else "Nf6", "best" if found else "blunder", 0 if found else 30, json.dumps({
                "fen_before": fen, "move_uci": line.split()[0] if found else played, "eval_cp": 100,
                "top_lines": [{"uci": line.split()[0], "san": sans[0], "eval_cp": 100, "pv_san": sans}],
            })),
        )
    connection.commit()
    return {"games": 24}


def add_rule(
    after: int = 20,
    connection: sqlite3.Connection = Depends(get_connection),
    user: sqlite3.Row = Depends(current_user),
) -> dict[str, int]:
    """A rule since ten days, twelve hasty games before it and some with more time since."""

    still, loose = "4k3/8/8/8/8/8/4P3/4K3 w - - 0 1", "r5k1/8/8/8/B7/8/8/6K1 w - - 0 1"
    connection.execute(
        "INSERT INTO rules (user_id, rule, games, started_at) VALUES (?, 'threatened', 20, datetime('now', '-10 days'))",
        (user["id"],),
    )
    for i in range(12 + after):
        game, slow = f"rule:{user['id']}:{i}", i % 3 if i < 12 else 4
        connection.execute(
            "INSERT INTO games (game_id, source, pgn, white_name, black_name, result, time_class, time_control, "
            "played_at) VALUES (?, 'pgn', '', 'me', 'a rival', '1-0', 'rapid', '600', "
            "strftime('%Y-%m-%dT%H:%M:%SZ', 'now', ?))", (game, f"-{30 * 24 - i if i < 12 else 8 * 24 - i} hours"),
        )
        connection.execute(
            "INSERT INTO reviews (review_id, user_id, game_id, user_color, status, depth_tier, grading_version) "
            "VALUES (?, ?, ?, 'white', 'complete', 'shallow', ?)", (game, user["id"], game, GRADING_VERSION),
        )
        moves = [(still, "e2e4", 10, 0)] * 6 + [(loose, "a4c6", 20 if k < slow else 2, 0 if k else 12) for k in range(4)]
        connection.executemany(
            "INSERT INTO review_moves (review_id, ply, san, is_user_move, phase, win_prob, delta_w, time_spent, "
            "clock_remaining, detail) VALUES (?, ?, '', 1, 'endgame', 0.5, ?, ?, 300, ?)",
            [(game, 2 * k + 1, loss, spent, json.dumps({"fen_before": fen, "move_uci": uci}))
             for k, (fen, uci, spent, loss) in enumerate(moves)],
        )
    connection.commit()
    return {"games": 12 + after}


def _sans(fen: str, line: str) -> list[str]:
    board, out = chess.Board(fen), []
    for uci in line.split():
        move = chess.Move.from_uci(uci)
        out.append(board.san(move))
        board.push(move)
    return out


def main() -> None:
    port = int(sys.argv[1]) if len(sys.argv) > 1 else 8765
    with tempfile.TemporaryDirectory() as folder:
        database = Path(folder) / "browser.db"
        app = create_app(str(database))
        connection = db.connect(database)
        seed_demo_positions(connection, POSITIONS)
        connection.close()
        app.router.routes.insert(0, APIRoute("/test/mistakes", add_mistakes, methods=["POST"]))
        app.router.routes.insert(0, APIRoute("/test/remembered", add_remembered, methods=["POST"]))
        app.router.routes.insert(0, APIRoute("/test/game", add_game, methods=["POST"]))
        app.router.routes.insert(0, APIRoute("/test/skills", add_skills, methods=["POST"]))
        app.router.routes.insert(0, APIRoute("/test/rule", add_rule, methods=["POST"]))
        app.router.routes.insert(0, APIRoute("/test/safe", add_safe_moves, methods=["POST"]))
        opening_cache.FETCH_JSON = explorer
        tablebase.FETCH_JSON = tables
        # Only the two moves above, or an engine would sometimes add its own.
        safe_moves.from_bank = lambda *_args, **_kwargs: None
        app.state.fetch_json = chesscom
        app.state.fetch_text = lambda *_args, **_kwargs: ""  # a Lichess account without games
        uvicorn.run(app, host="127.0.0.1", port=port, log_level="warning")


if __name__ == "__main__":
    main()
