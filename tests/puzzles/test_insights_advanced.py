"""Advanced Insights: Tier 3, volatility steering, C.5 practice flags."""

from __future__ import annotations

import json
import sqlite3

import pytest

from server import db
from server.insights_metrics import (
    compute_run_trend,
    compute_tier1_metrics,
    persist_practice_flags,
)
from server.mistakes_run import _start_run
from server.reviews import GRADING_VERSION
from datetime import datetime, timezone


@pytest.fixture
def connection(tmp_path) -> sqlite3.Connection:
    conn = db.connect(tmp_path / "adv.db")
    conn.execute(
        "INSERT INTO users (username, email, password_hash, password_salt) "
        "VALUES ('u', 'u@ex.com', 'x', 'y')"
    )
    conn.commit()
    return conn


def _seed(
    connection: sqlite3.Connection,
    *,
    game_id: str,
    review_id: str,
    result: str,
    played_at: str,
    moves: list[dict],
    accuracy: float = 70.0,
) -> None:
    user_id = int(connection.execute("SELECT id FROM users").fetchone()["id"])
    pgn = (
        f'[Event "Live"]\n[White "alice"]\n[Black "bob"]\n[Result "{result}"]\n'
        f'[UTCTime "{played_at[11:19]}"]\n\n1. e4 e5 *\n'
    )
    connection.execute(
        "INSERT INTO games (game_id, source, pgn, white_name, black_name, "
        "white_rating, black_rating, result, played_at) "
        "VALUES (?, 'chesscom', ?, 'alice', 'bob', 1500, 1500, ?, ?)",
        (game_id, pgn, result, played_at),
    )
    connection.execute(
        "INSERT INTO reviews (review_id, user_id, game_id, user_color, depth_tier, "
        "status, progress, accuracy, total_loss, loss_type, grading_version) "
        "VALUES (?, ?, ?, 'white', 'shallow', 'complete', 1, ?, 30, 'cliff', ?)",
        (review_id, user_id, game_id, accuracy, GRADING_VERSION),
    )
    for m in moves:
        detail = {
            "fen_before": m.get("fen", "rnbqkbnr/pppppppp/8/8/4P3/8/PPPP1PPP/RNBQKBNR b KQkq - 0 1"),
            "fen_after": "x",
            "move_uci": m["uci"],
            "eval_cp": 20,
            "top_lines": m.get(
                "lines",
                [
                    {"uci": "e2e4", "san": "e4", "eval_cp": 40},
                    {"uci": "d2d4", "san": "d4", "eval_cp": 30},
                ],
            ),
        }
        connection.execute(
            "INSERT INTO review_moves ("
            "review_id, ply, san, is_user_move, phase, is_book, win_prob, delta_w, "
            "volatility, findability, detail"
            ") VALUES (?, ?, ?, ?, 'middlegame', 0, ?, ?, ?, ?, ?)",
            (
                review_id,
                m["ply"],
                m["san"],
                int(m.get("is_user", True)),
                m.get("wp", 0.5),
                m.get("dw", 5),
                m.get("vol", 40),
                m.get("findability"),
                json.dumps(detail),
            ),
        )
    connection.commit()


def test_tier3_tilt_and_after_loss(connection: sqlite3.Connection) -> None:
    # Session: win, loss, then another game shortly after (post-loss)
    _seed(
        connection,
        game_id="g1",
        review_id="r1",
        result="1-0",
        played_at="2026-06-01T12:00:00",
        moves=[{"ply": 1, "san": "e4", "uci": "e2e4", "vol": 20}],
        accuracy=80,
    )
    _seed(
        connection,
        game_id="g2",
        review_id="r2",
        result="0-1",
        played_at="2026-06-01T12:30:00",
        moves=[{"ply": 1, "san": "e4", "uci": "e2e4", "vol": 30}],
        accuracy=50,
    )
    _seed(
        connection,
        game_id="g3",
        review_id="r3",
        result="0-1",
        played_at="2026-06-01T13:00:00",
        moves=[{"ply": 1, "san": "e4", "uci": "e2e4", "vol": 25}],
        accuracy=55,
    )
    metrics = compute_tier1_metrics(connection, review_ids=["r1", "r2", "r3"])
    t3 = metrics["tier3"]
    assert t3["sessions"] == 1
    assert t3["after_loss"]["n"] == 1
    assert len(t3["by_session_index"]) >= 2


def test_steering_is_the_change_a_move_makes(connection: sqlite3.Connection) -> None:
    """The sharpness before a move is mostly the opponent's doing."""

    _seed(
        connection, game_id="gs", review_id="rs", result="1-0",
        played_at="2026-06-01T15:00:00",
        moves=[
            {"ply": ply, "san": "e4", "uci": "e2e4", "is_user": ply % 2 == 1, "vol": vol}
            for ply, vol in enumerate([20, 50, 40, 70], start=1)
        ],
    )
    steer = compute_tier1_metrics(connection, review_ids=["rs"])["volatility_steering"]

    assert steer["mean_change"] == pytest.approx(30.0)
    assert steer["opponent_mean_change"] == pytest.approx(-10.0)
    assert steer["n"] == 2


def test_practice_flags_and_persist(connection: sqlite3.Connection) -> None:
    user_id = int(connection.execute("SELECT id FROM users").fetchone()["id"])
    _seed(
        connection,
        game_id="gp",
        review_id="rp",
        result="0-1",
        played_at="2026-06-01T16:00:00",
        moves=[
            {
                "ply": 5,
                "san": "Qh5",
                "uci": "d1h5",
                "dw": 30,
                "vol": 65,
                "findability": 75,
                "fen": "rnbqkbnr/pppp1ppp/8/4p3/4P3/8/PPPP1PPP/RNBQKBNR w KQkq - 0 2",
                "lines": [
                    {"uci": "g1f3", "san": "Nf3", "eval_cp": 40},
                    {"uci": "d1h5", "san": "Qh5", "eval_cp": -80},
                ],
            },
            {
                "ply": 7,
                "san": "a3",
                "uci": "a2a3",
                "dw": 5,
                "vol": 20,
                "findability": 80,
            },
        ],
    )
    metrics = compute_tier1_metrics(connection, review_ids=["rp"])
    pf = metrics["practice_flags"]
    assert pf["count"] == 1
    assert pf["items"][0]["san"] == "Qh5"
    assert pf["items"][0]["findability"] == 75

    connection.execute(
        "INSERT INTO insight_runs (run_id, user_id, chesscom_handle, window_days, "
        "time_class, status) VALUES ('run1', ?, 'alice', 7, 'blitz', 'complete')",
        (user_id,),
    )
    connection.commit()
    mistake_run = _start_run(
        connection, user_id, "alice", datetime(2026, 5, 1, tzinfo=timezone.utc)
    )
    n = persist_practice_flags(
        connection,
        run_id="run1",
        user_id=user_id,
        practice=pf,
        mistake_run_id=mistake_run,
    )
    assert n == 1
    row = connection.execute(
        "SELECT * FROM insight_flags WHERE run_id = 'run1'"
    ).fetchone()
    assert row is not None
    assert row["puzzle_id"] is not None
    puzzle = connection.execute(
        "SELECT * FROM mistake_puzzles WHERE id = ?", (row["puzzle_id"],)
    ).fetchone()
    assert puzzle is not None
    assert puzzle["best_move"] == "g1f3"


def _trend_game(i: int, loss: float) -> dict:
    return {
        "game_id": f"g{i}", "accuracy": 80.0 - loss / 10 + i % 3, "blunders": i % 2,
        "total_delta_w": loss + i % 5, "points": float(i % 2), "expected_points": 0.5,
    }


def test_trend_compares_new_games_per_game(connection: sqlite3.Connection) -> None:
    """Shared games are left out, and only a real change becomes a highlight."""

    user_id = int(connection.execute("SELECT id FROM users").fetchone()["id"])
    before = [_trend_game(i, 60.0) for i in range(20)]
    for run_id, created, stored in (
        ("old", "2026-05-01 00:00:00", {"game_explorer": before}),
        ("new", "2026-06-01 00:00:00", None),
        ("later", "2026-07-01 00:00:00", {"game_explorer": []}),
    ):
        connection.execute(
            "INSERT INTO insight_runs (run_id, user_id, chesscom_handle, source, window_days, "
            "time_class, status, games_analyzed, metrics, created_at) "
            "VALUES (?, ?, 'alice', 'chesscom', 30, 'blitz', 'complete', 20, ?, ?)",
            (run_id, user_id, json.dumps(stored) if stored else None, created),
        )
    connection.commit()

    def trend(games: list[dict]) -> dict:
        out = compute_run_trend(
            connection, user_id=user_id, run_id="new", handle="alice", window_days=30,
            time_class="blitz", current_metrics={"game_explorer": games},
        )
        assert out is not None and out["previous_run_id"] == "old"
        return out

    # Rated games alone are another question than all games.
    assert compute_run_trend(
        connection, user_id=user_id, run_id="new", handle="alice", window_days=30,
        time_class="blitz", rated_only=True, current_metrics={"game_explorer": before},
    ) is None

    better = trend(before[10:] + [_trend_game(i, 30.0) for i in range(100, 115)])
    assert (better["new_games"], better["compared_with"]) == (15, 10)
    loss = next(r for r in better["rows"] if r["key"] == "loss")
    assert loss["better"] and loss["level"] == "clear"
    assert loss["delta"] == pytest.approx(-30.0, abs=1.0)
    assert any("given away" in h and "improved" in h for h in better["highlights"])

    same = trend([_trend_game(i, 60.0) for i in range(100, 120)])
    assert same["highlights"] == ["Nothing changed by more than your games normally vary."]

    few = trend(before + [_trend_game(i, 30.0) for i in range(100, 103)])
    assert few["rows"] == [] and "too few" in few["highlights"][0]


def test_compute_run_trend_none_without_prior(connection: sqlite3.Connection) -> None:
    user_id = int(connection.execute("SELECT id FROM users").fetchone()["id"])
    assert (
        compute_run_trend(
            connection,
            user_id=user_id,
            run_id="solo",
            handle="alice",
            window_days=7,
            time_class="blitz",
            current_metrics={"fixable_loss": 10},
        )
        is None
    )
